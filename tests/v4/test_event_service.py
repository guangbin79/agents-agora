"""Req: F375 — P3-9 EventRecord/v4-events 追加族/EventService 测试（TDD 先红后绿）。

模型九字段恰一 frozen／标量严格；store 追加族（独立高水位 v4_event 禁
复用 v3 event）派号/同 id 幂等异载荷拒/重启不重号/契约同闸重开不
corruption；service scope 三级＋无主事件非 root 不可见＋过滤＋cursor
keyset 分页＋list 零写；report actor 防伪/未知键/机器 kind 白名单且
kind 闸先于文本闸/控制字符与孤代理/metadata 形状/携 task_id TOCTOU
回滚零账；限流仅首次 mutate 消耗/replay 零消耗/超限 unavailable 零事
件零 operation/默认 process-local 60/min 滑窗；record_internal 保业
务 actor/独立 operation 自持/白名单与限流豁免/文本闸照走/嵌套 UoW 拒。
"""
import dataclasses
import json
import unittest

from agorad.api import ApiError
from agorad.application.event import EventService, ProcessRateLimiter
from agorad.application.operation import OperationService
from agorad.domain import Event
from agorad.gitstore import GitStore, NoActiveUnitOfWork, StorageError
from agorad.model import Role
from agorad.model.event import EVENT_FIELDS, MACHINE_KINDS, EventRecord
from tests import v3_harness as harness

NOW = 1_700_000_000_000
_EID_N = [0]


def _next_eid():
    _EID_N[0] += 1
    return "ev-" + f"{_EID_N[0]:012x}"


def _ev(**kw):
    fields = {"id": "ev-" + "a" * 12, "type": "event", "sequence": 7,
              "task_id": "ag-1", "actor_principal_id": "pr-1",
              "kind": "gate_deny", "body": "denied", "metadata": {"rc": 1},
              "created_at_ms": NOW}
    fields.update(kw)
    return EventRecord(**fields)


def _event_dict(eid=None, **kw):
    d = {"id": eid or _next_eid(), "type": "event", "sequence": 0,
         "task_id": None, "actor_principal_id": "pr-1", "kind": "gate_deny",
         "body": "denied", "metadata": {}, "created_at_ms": NOW}
    d.update(kw)
    return d


class _Tasks:
    """visible_task_ids 单源桩：(actor, role)→vis 回放并记录调用；
    queue 非空时逐次弹出（TOCTOU 漂移注入面）。"""

    def __init__(self, vis):
        self._vis = {(a, Role(r) if isinstance(r, str) else r): v
                     for (a, r), v in vis.items()}
        self.calls = []
        self.queue = []

    def visible_task_ids(self, actor, role):
        self.calls.append((actor, role))
        if self.queue:
            return self.queue.pop(0)
        return self._vis.get((actor, role), set())


class _Limiter:
    """acquire 计数桩：calls 计数＋answers 逐次弹出（缺省全 True）。"""

    def __init__(self, answers=None):
        self.calls = []
        self.answers = list(answers or [])

    def acquire(self, principal_id, kind):
        self.calls.append((principal_id, kind))
        return self.answers.pop(0) if self.answers else True


def _event_paths(state_path):
    paths = harness.GitJournalObserver(state_path).paths()
    return sorted(p for p in paths if p.startswith("objects/v4-events/"))


def _op_paths(state_path, action):
    paths = harness.GitJournalObserver(state_path).paths()
    return sorted(p for p in paths if p.startswith("objects/v4-operations/")
                  and f":{action}:" in p)


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)
        self.now = NOW
        self.ops = OperationService(self.store, clock=lambda: self.now)
        self.tasks = _Tasks({("pr-root", "root"): None,
                             ("pr-d1", "dispatcher"): {"ag-1", "ag-2"},
                             ("pr-w1", "worker"): {"ag-1"}})
        self.svc = EventService(self.store, self.ops, tasks=self.tasks,
                                clock=lambda: self.now)

    def reopen(self) -> GitStore:
        return GitStore(self.home.state)

    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code,
                         f"{code}: {cm.exception.message}")

    def _matrix(self, fn, bads, code="invalid_argument"):
        for bad in bads:
            with self.subTest(bad=repr(bad)[:60]):
                self._code(lambda b=bad: fn(b), code)

    def _no_op(self, actor, action, op):
        self.assertIsNone(self.store.get_operation(actor, action, op),
                          f"零 operation 违例: {action}/{op}")

    def _put_task(self, tid):
        d = {"id": tid, "state": "running", "title": "t", "goal": "g",
             "owner_principal_id": "pr-root", "version": 0,
             "created_at_ms": NOW, "updated_at_ms": NOW, "after": []}
        with self.store.uow():
            self.store.put_task_v4(d)

    def _put(self, eid=None, **kw):
        with self.store.uow():
            return self.store.put_event_v4(_event_dict(eid, **kw))

    def _seed(self, *events):
        """按序种事件（store 派 sequence），返回 (id, sequence) 列表。"""
        return [(r["id"], r["sequence"])
                for kw in events for r in [self._put(**kw)]]


class TestEventModel(_Base):
    def test_nine_fields_frozen_type_event(self):  # Req: F375
        self.assertTrue(EventRecord.__dataclass_params__.frozen)
        self.assertEqual([f.name for f in dataclasses.fields(EventRecord)],
                         list(EVENT_FIELDS))
        self.assertEqual(_ev().type, "event")
        self.assertFalse(hasattr(_ev(), "state"))
        self.assertFalse(hasattr(_ev(), "version"))
        with self.assertRaises(AttributeError):
            _ev().body = "x"  # frozen 不可变

    def test_metadata_snapshot_isolated(self):  # Req: F375 — 评审环 R2
        shared = {"rc": 1}
        rec = _ev(metadata=shared)
        shared["rc"] = 2  # 事后致变不得穿透快照
        self.assertEqual(rec.metadata, {"rc": 1})

    def test_id_format_and_scalar_invariants(self):  # Req: F375
        self.assertEqual(_ev(id="ev-" + "0" * 12).id, "ev-" + "0" * 12)
        self._matrix(lambda b: _ev(**b),
                     [{"id": "x-" + "a" * 12}, {"id": "ev-" + "a" * 11},
                      {"id": "ev-" + "A" * 12}, {"id": "ev-" + "a" * 13},
                      {"id": "ev:1"}, {"id": ""}, {"id": 5},
                      {"type": "record"}, {"type": 5},
                      {"sequence": True}, {"sequence": -1},
                      {"sequence": 1.0}, {"sequence": "7"},
                      {"task_id": 5}, {"task_id": ""},
                      {"actor_principal_id": ""}, {"actor_principal_id": 5},
                      {"kind": ""}, {"kind": 5},
                      {"body": ""}, {"body": 5}, {"body": None},
                      {"metadata": []}, {"metadata": None},
                      {"metadata": {1: "x"}},
                      {"created_at_ms": True}, {"created_at_ms": 1.5},
                      {"created_at_ms": "x"}])
        self.assertEqual(_ev(task_id=None).task_id, None)  # 无主事件合法
        self.assertEqual(sorted(MACHINE_KINDS),
                         ["auth_denied", "gate_deny", "plugin_error"])


class TestEventStore(_Base):
    def test_put_allocates_sequence_requires_zero(self):  # Req: F375
        with self.assertRaises(NoActiveUnitOfWork):
            self.store.put_event_v4(_event_dict())
        with self.assertRaises(StorageError), self.store.uow():
            self.store.put_event_v4(_event_dict(sequence=9))
        with self.store.uow():
            one = self.store.put_event_v4(_event_dict())
            two = self.store.put_event_v4(_event_dict())
        self.assertEqual([one["sequence"], two["sequence"]], [1, 2])
        got = dict(one)
        got["body"] = "tampered"  # 深拷贝：外部改动不入账
        self.assertEqual(self.store.get_event_v4(one["id"])["body"], "denied")

    def test_object_path_family_and_header(self):  # Req: F375
        row = self._put()
        paths = _event_paths(self.home.state)
        self.assertEqual(len(paths), 1)
        self.assertRegex(
            paths[0],
            r"^objects/v4-events/[0-9a-f]{2}/[0-9a-f]{2}/"
            r"[0-9]{20}\.json$")
        self.assertEqual(int(paths[0].rsplit("/", 1)[1][:20]),
                         row["sequence"])
        obs = harness.GitJournalObserver(self.home.state)
        obj = json.loads(obs.blob(obs.paths()[paths[0]]).decode())
        self.assertEqual(obj["kind"], "v4_event")  # 对象头 kind 独立族
        self.assertEqual(obj["id"], row["sequence"])  # 追加族头 id＝seq
        self.assertEqual(obj["data"]["id"], row["id"])
        self.assertEqual(obj["version"], 1)
        self.assertEqual(obj["data"]["sequence"], row["sequence"])

    def test_id_idempotent_same_payload_diff_rejected(self):  # Req: F375
        row = self._put(task_id="ag-9", body="first")
        paths = _event_paths(self.home.state)
        with self.store.uow():  # 同 id 同载荷（除 sequence）幂等返原
            again = self.store.put_event_v4(
                _event_dict(row["id"], task_id="ag-9", body="first"))
        self.assertEqual(again["sequence"], row["sequence"])
        self.assertEqual(_event_paths(self.home.state), paths)  # 零新对象
        with self.assertRaises(StorageError), self.store.uow():
            self.store.put_event_v4(  # 同 id 异载荷拒
                _event_dict(row["id"], task_id="ag-9", body="second"))

    def test_restart_persistence_no_renumber(self):  # Req: F375
        self._seed({"kind": "gate_deny"}, {"kind": "auth_denied"})
        fresh = self.reopen()
        self.assertEqual([r["sequence"] for r in fresh.events_v4_all()],
                         [1, 2])
        with fresh.uow():  # 高水位恢复：重启后续号不重号
            three = fresh.put_event_v4(_event_dict())
        self.assertEqual(three["sequence"], 3)
        self.assertEqual(len(_event_paths(self.home.state)), 3)

    def test_v3_event_key_independence(self):  # Req: F375
        with self.store.uow():  # v3 族先占 seq=1（独立高水位互不侵扰）
            self.store.append_event(Event(seq=0, ts_ms=1, actor="a",
                                          event="e"))
        with self.store.uow():  # v4 族独立派号自 1 起，禁复用 "event" 键
            row = self.store.put_event_v4(_event_dict())
        self.assertEqual(row["sequence"], 1)
        with self.store.uow():  # v3 族继续自 2 起
            self.store.append_event(Event(seq=0, ts_ms=2, actor="a",
                                          event="e2"))
        self.assertEqual([r.seq for r in self.store.events_all()], [1, 2])
        self.assertEqual([r["sequence"] for r in self.store.events_v4_all()],
                         [1])

    def test_overlay_read_your_writes(self):  # Req: F375
        with self.store.uow():
            row = self.store.put_event_v4(_event_dict())
            self.assertEqual(len(self.store.events_v4_all()), 1)
            self.assertIsNotNone(self.store.get_event_v4(row["id"]))
        self.assertEqual(len(self.store.events_v4_all()), 1)  # 提交后可见

    def test_invalid_write_rejected_and_reopen_clean(self):  # Req: F375
        bads = [_event_dict(extra=1), _event_dict(type="record"),
                _event_dict(sequence=True), _event_dict(metadata={1: "x"}),
                _event_dict(id="ev-" + "z" * 12), _event_dict(body=""),
                _event_dict(created_at_ms=1.5)]
        for bad in bads:
            with self.subTest(bad=sorted(bad)):
                with self.assertRaises(StorageError), self.store.uow():
                    self.store.put_event_v4(bad)
        fresh = self.reopen()  # 拒写零动土：重开不 corruption
        self.assertEqual(fresh.events_v4_all(), [])

    def test_get_by_id_and_all_order(self):  # Req: F375
        rows = self._seed({"body": "one"}, {"body": "two"},
                          {"body": "three"})
        self.assertEqual([r["sequence"] for r in self.store.events_v4_all()],
                         [1, 2, 3])  # sequence 升序回放
        self.assertEqual(self.store.get_event_v4(rows[1][0])["body"], "two")
        self.assertIsNone(self.store.get_event_v4("ev-" + "c" * 12))
        self.assertIsNone(self.store.get_event_v4(5))  # 非 str 同形 null


class TestEventServiceList(_Base):
    def _tree(self):
        """种 4 事件：ag-1×2（pr-d1 两种 kind）、ag-2×1、无主×1。"""
        self._seed({"task_id": "ag-1", "actor_principal_id": "pr-d1",
                    "kind": "gate_deny", "body": "e1"},
                   {"task_id": "ag-1", "actor_principal_id": "pr-d1",
                    "kind": "plugin_error", "body": "e2"},
                   {"task_id": "ag-2", "actor_principal_id": "pr-d1",
                    "kind": "gate_deny", "body": "e3"},
                   {"task_id": None, "actor_principal_id": "pr-d1",
                    "kind": "gate_deny", "body": "e4"})

    def test_scope_three_levels_null_task_invisible(self):  # Req: F375
        self._tree()
        self.assertEqual(len(self.svc.list("pr-root", "root")["items"]), 4)
        d1 = self.svc.list("pr-d1", "dispatcher")
        self.assertEqual([i["body"] for i in d1["items"]],
                         ["e1", "e2", "e3"])  # 闭包内 ag-1/ag-2，无主不可见
        w1 = self.svc.list("pr-w1", "worker")
        self.assertEqual([i["body"] for i in w1["items"]],
                         ["e1", "e2"])  # assignee 集 ag-1
        self.assertEqual(self.tasks.calls[-1],
                         ("pr-w1", Role.WORKER))  # 单源透传 (actor, Role)
        self.assertEqual(sorted(self.svc.list("pr-root", "root")["items"][0]),
                         sorted(EVENT_FIELDS))  # items 九键恰一

    def test_task_actor_kind_filters_after_scope(self):  # Req: F375
        self._tree()
        d1 = self.svc.list("pr-d1", "dispatcher", task_id="ag-1",
                           kind="gate_deny")
        self.assertEqual([i["body"] for i in d1["items"]], ["e1"])
        d1 = self.svc.list("pr-d1", "dispatcher", actor="pr-d1",
                           task_id="ag-2")
        self.assertEqual([i["body"] for i in d1["items"]], ["e3"])
        self.assertEqual(self.svc.list("pr-w1", "worker", task_id="ag-2")
                         ["items"], [])  # 过滤在 scope 后：foreign 空页
        root = self.svc.list("pr-root", "root", task_id="ag-1",
                             actor="pr-d1", kind="plugin_error")
        self.assertEqual([i["body"] for i in root["items"]], ["e2"])

    def test_cursor_keyset_pagination_stable(self):  # Req: F375
        self._tree()
        page1 = self.svc.list("pr-d1", "dispatcher", limit=2)
        self.assertEqual([i["body"] for i in page1["items"]], ["e1", "e2"])
        self.assertEqual(page1["next_cursor"], 2)  # 末条 sequence 且有余量
        page2 = self.svc.list("pr-d1", "dispatcher", limit=2,
                              cursor=page1["next_cursor"])
        self.assertEqual([i["body"] for i in page2["items"]], ["e3"])
        self.assertIsNone(page2["next_cursor"])  # 无余量 None
        self.assertIsNone(self.svc.list("pr-d1", "dispatcher",
                                        limit=50)["next_cursor"])
        seen = [i["body"] for p in (page1, page2) for i in p["items"]]
        self.assertEqual(seen, ["e1", "e2", "e3"])  # 跨页无漏无重

    def test_list_cursor_limit_validation(self):  # Req: F375
        self._matrix(lambda kw: self.svc.list("pr-root", "root", **kw),
                     [{"cursor": True}, {"cursor": -1}, {"cursor": 1.0},
                      {"cursor": "2"}, {"limit": 0}, {"limit": 51},
                      {"limit": True}, {"limit": "5"}, {"task_id": ""},
                      {"task_id": 5}, {"actor": ""}, {"actor": 5},
                      {"kind": ""}, {"kind": 5}])
        self._code(lambda: self.svc.list("", "root"), "invalid_argument")
        self._code(lambda: self.svc.list("pr-root", "boss"),
                   "invalid_argument")

    def test_list_zero_writes(self):  # Req: F375
        self._tree()
        txs, head = self.store.tx_count, self.store.head
        for _ in range(3):
            self.svc.list("pr-d1", "dispatcher", limit=1)
        self.assertEqual(self.store.tx_count, txs)  # list 零写零 tx
        self.assertEqual(self.store.head, head)

    def test_tasks_none_nonroot_state_conflict(self):  # Req: F375
        svc = EventService(self.store, self.ops, tasks=None,
                           clock=lambda: self.now)
        self._tree()
        self._code(lambda: svc.list("pr-d1", "dispatcher"),
                   "state_conflict")  # tasks=None 非 root
        self.assertEqual(len(svc.list("pr-root", "root")["items"]), 4)


class _ReportBase(_Base):
    """report/record_internal 共用：task ag-1 在案＋三角色 vis。"""

    def setUp(self):
        super().setUp()
        self._put_task("ag-1")

    def report(self, actor="pr-w1", role="worker", params=None,
               operation_id="ev-op-1"):
        params = params if params is not None else {
            "kind": "gate_deny", "body": "hook denied"}
        return self.svc.report(actor, role, params, operation_id)


class TestEventServiceReport(_ReportBase):
    def test_actor_anti_spoof_and_param_gates(self):  # Req: F375
        # 任何 actor 键＝未知键拒（actor 恒取认证 principal）
        self._matrix(lambda p: self.report(params=p),
                     [{"kind": "gate_deny", "body": "b", "actor": "pr-x"},
                      {"kind": "gate_deny", "body": "b",
                       "actor_principal_id": "x"}])
        row = self.report(actor="pr-w1")
        self.assertEqual(row["actor_principal_id"], "pr-w1")  # 防伪：恒认证者
        self.assertEqual(row["kind"], "gate_deny")

    def test_machine_kinds_gate_before_text_gate(self):  # Req: F375
        self._matrix(lambda k: self.report(params={"kind": k,
                                                   "body": "\x07bad"}),
                     ["note", "done", "custom", "", None, 5,
                     ["gate_deny"], {"a": 1}])  # unhashable 错型也 400 类
        # kind 闸先于文本闸：坏 kind＋坏 body 的报错指 kind
        with self.assertRaises(ApiError) as cm:
            self.report(params={"kind": "note", "body": "\x07"})
        self.assertIn("kind", cm.exception.message)
        self._no_op("pr-w1", "event_report", "ev-op-1")  # 零 operation
        for kind in sorted(MACHINE_KINDS):  # 三机器 kind 全放行
            row = self.report(params={"kind": kind, "body": "b"},
                              operation_id=f"ev-mk-{kind}")
            self.assertEqual(row["kind"], kind)

    def test_param_shape_gates_zero_operation(self):  # Req: F375
        self._matrix(lambda p: self.report(params=p),
                     ["not-a-dict",
                      {},                                  # kind 缺
                      {"kind": "gate_deny"},               # body 缺
                      {"kind": "gate_deny", "body": ""},   # body 空
                      {"kind": "gate_deny", "body": 5},
                      {"kind": "gate_deny", "body": "b", "oops": 1},
                      {"kind": "gate_deny", "body": "b", "task_id": ""},
                      {"kind": "gate_deny", "body": "b", "task_id": 5},
                      {"kind": "gate_deny", "body": "b", "metadata": []},
                      {"kind": "gate_deny", "body": "b",
                       "metadata": {1: "x"}},
                      {"kind": "gate_deny", "body": "b",
                       "metadata": {"k": {"set": {1, 2}}}},  # 非 JSON 值
                      {"kind": "gate_deny", "body": "b\x07"},  # C0
                      {"kind": "gate_deny", "body": "b\x7f"},  # DEL
                      {"kind": "gate_deny", "body": "b\x85"},  # C1
                      {"kind": "gate_deny", "body": "b\x1b"},  # ESC
                      {"kind": "gate_deny", "body": "b\xa0"},  # NBSP 拒（钉向）
                      {"kind": "gate_deny", "body": "b",
                       "metadata": {"k": "v\x00"}},  # 嵌套串控制符
                      {"body": "b", "kind": "gate_deny",  # 混型未知键可排序
                       3: "x", "zz": 1}])
        self._matrix(lambda p: self.report(params=p),  # 孤代理 encode 闸
                     [{"kind": "gate_deny", "body": "b\ud800"},
                      {"kind": "gate_deny", "body": "b",
                       "metadata": {"k": "v\udfff"}}])
        self._no_op("pr-w1", "event_report", "ev-op-1")

    def test_depth_and_charset_gates(self):  # Req: F375 — 评审环 R1
        def _nested(n):  # n 层 dict 包裹标量
            v = 1
            for _ in range(n):
                v = {"k": v}
            return v
        self.report(params={  # 深度 32 层（标量落深 32）放行
            "kind": "gate_deny", "body": "b",
            "metadata": {"m": _nested(31)}}, operation_id="ev-depth-ok")
        self._code(lambda: self.report(params={  # 33 层拒（asdict 前闸）
            "kind": "gate_deny", "body": "b",
            "metadata": {"m": _nested(32)}}), "invalid_argument")
        self._code(lambda: self.svc.record_internal(  # internal 同闸
            "pr-biz", "k", "b", metadata={"m": _nested(32)}),
            "invalid_argument")
        self._code(lambda: self.report(actor="p:evil"),  # store 段字符集
                   "invalid_argument")  # 400 类（原先裸 StorageError）
        self._code(lambda: self.report(operation_id="bad op id"),
                   "invalid_argument")
        self._no_op("pr-w1", "event_report", "ev-op-1")  # 全零 operation

    def test_text_tabs_newlines_allowed(self):  # Req: F375
        row = self.report(params={"kind": "plugin_error",
                                  "body": "line1\nline2\ttab\r",
                                  "metadata": {"msg": "a\tb\nc\rd"}})
        self.assertEqual(row["body"], "line1\nline2\ttab\r")
        self.assertEqual(row["metadata"], {"msg": "a\tb\nc\rd"})

    def test_task_scope_gates_zero_operation(self):  # Req: F375
        self._code(lambda: self.report(params={  # task 缺席
            "kind": "gate_deny", "body": "b", "task_id": "ag-404"}),
            "not_found")
        self._no_op("pr-w1", "event_report", "ev-op-1")
        self.tasks.queue = [{"ag-1"}, set()]  # TOCTOU：外层过、窗内收缩
        self._code(lambda: self.report(params={  # mutate 内复核拒
            "kind": "gate_deny", "body": "b", "task_id": "ag-1"}),
            "unauthorized")
        self.assertEqual(len(self.tasks.calls), 2)  # 外层＋mutate 各一
        self._no_op("pr-w1", "event_report", "ev-op-1")  # 漂移回滚零账
        self.assertEqual(self.store.events_v4_all(), [])
        row = self.report(params={  # vis 内放行
            "kind": "gate_deny", "body": "b", "task_id": "ag-1"})
        self.assertEqual(row["task_id"], "ag-1")
        row = self.report(actor="pr-root", role="root", params={  # 免 scope
            "kind": "gate_deny", "body": "b", "task_id": "ag-1"},
            operation_id="ev-op-root")
        self.assertEqual(row["task_id"], "ag-1")
        self._code(lambda: self.report(  # root 免 scope 不免存在性
            actor="pr-root", role="root",
            params={"kind": "gate_deny", "body": "b", "task_id": "ag-404"},
            operation_id="ev-op-root2"), "not_found")

    def test_idempotent_replay_same_operation(self):  # Req: F375
        lim = _Limiter()
        svc = EventService(self.store, self.ops, tasks=self.tasks,
                           rate_limiter=lim, clock=lambda: self.now)
        params = {"kind": "auth_denied", "body": "b", "task_id": "ag-1"}
        first = svc.report("pr-w1", "worker", params, "ev-op-re")
        again = svc.report("pr-w1", "worker", params, "ev-op-re")
        self.assertEqual(again["sequence"], first["sequence"])
        self.assertEqual(len(self.store.events_v4_all()), 1)  # 零新事件
        self.assertEqual(len(lim.calls), 1)  # replay 零限流消耗
        with self.assertRaises(ApiError) as cm:  # 异载荷幂等冲突
            svc.report("pr-w1", "worker",
                       {"kind": "auth_denied", "body": "c"}, "ev-op-re")
        self.assertEqual(cm.exception.code, "idempotency_conflict")


class TestEventRateLimit(_ReportBase):
    def test_over_limit_unavailable_zero_ledger(self):  # Req: F375
        lim = _Limiter(answers=[True, True, False])
        svc = EventService(self.store, self.ops, tasks=self.tasks,
                           rate_limiter=lim, clock=lambda: self.now)
        p = {"kind": "gate_deny", "body": "b"}
        svc.report("pr-w1", "worker", p, "ev-rl-1")
        svc.report("pr-w1", "worker", p, "ev-rl-2")
        with self.assertRaises(ApiError) as cm:
            svc.report("pr-w1", "worker", p, "ev-rl-3")
        self.assertEqual(cm.exception.code, "unavailable")
        self.assertEqual(len(self.store.events_v4_all()), 2)  # 零新事件
        self._no_op("pr-w1", "event_report", "ev-rl-3")  # 零 operation
        self.assertEqual(lim.calls, [("pr-w1", "gate_deny")] * 3)

    def test_rate_checked_after_other_gates_before_put(self):  # Req: F375
        lim = _Limiter(answers=[False])
        svc = EventService(self.store, self.ops, tasks=self.tasks,
                           rate_limiter=lim, clock=lambda: self.now)
        # kind/text 闸先行（零 operation、零 acquire）
        self._code(lambda: svc.report("pr-w1", "worker",
                                      {"kind": "note", "body": "b"},
                                      "ev-ro-1"), "invalid_argument")
        self.assertEqual(lim.calls, [])
        self._code(lambda: svc.report("pr-w1", "worker",
                                      {"kind": "gate_deny", "body": "b",
                                       "task_id": "ag-404"},
                                      "ev-ro-2"), "not_found")
        self.assertEqual(lim.calls, [])  # task 复核先于 acquire
        self._code(lambda: svc.report("pr-w1", "worker",
                                      {"kind": "gate_deny", "body": "b"},
                                      "ev-ro-3"), "unavailable")
        self.assertEqual(self.store.events_v4_all(), [])

    def test_default_process_local_limiter(self):  # Req: F375
        lim = ProcessRateLimiter(clock=lambda: 1000)
        for _ in range(60):
            self.assertTrue(lim.acquire("pr-1", "gate_deny"))
        self.assertFalse(lim.acquire("pr-1", "gate_deny"))  # 61 拒
        self.assertTrue(lim.acquire("pr-1", "auth_denied"))  # 异 kind 独立窗
        self.assertTrue(lim.acquire("pr-2", "gate_deny"))    # 异 principal
        self.assertTrue(  # process-local：新实例＝新 quota（重启语义）
            ProcessRateLimiter(clock=lambda: 1000).acquire("pr-1",
                                                           "gate_deny"))
        clock = {"now": 1000}  # 滑窗：60s 后最老记录出窗
        slid = ProcessRateLimiter(clock=lambda: clock["now"])
        for _ in range(60):
            self.assertTrue(slid.acquire("p", "k"))
        self.assertFalse(slid.acquire("p", "k"))
        clock["now"] = 1000 + 60_000
        self.assertTrue(slid.acquire("p", "k"))


class TestRecordInternal(_ReportBase):
    def test_business_actor_and_independent_operation(self):  # Req: F375
        row = self.svc.record_internal("pr-biz", "dispatch_tick", "ticked",
                                       task_id="ag-1")
        self.assertEqual(row["actor_principal_id"], "pr-biz")  # 业务 actor
        self.assertEqual(row["kind"], "dispatch_tick")  # 业务 kind 开放
        self.assertEqual(row["task_id"], "ag-1")
        self.assertEqual(row["sequence"], 1)
        ops = _op_paths(self.home.state, "event_record_internal")
        self.assertEqual(len(ops), 1)  # 独立 operation 自持
        self.assertIn("pr-biz:event_record_internal:", ops[0])
        self.svc.record_internal("pr-biz", "dispatch_tick", "again")
        ops = _op_paths(self.home.state, "event_record_internal")
        self.assertEqual(len(ops), 2)
        self.assertNotEqual(ops[0].rsplit(":", 1)[1].split("/")[0],
                            ops[1].rsplit(":", 1)[1].split("/")[0])
        self.assertEqual([r["sequence"] for r in self.store.events_v4_all()],
                         [1, 2])

    def test_skips_whitelist_and_rate_limit(self):  # Req: F375
        lim = _Limiter(answers=[False])
        svc = EventService(self.store, self.ops, tasks=self.tasks,
                           rate_limiter=lim, clock=lambda: self.now)
        row = svc.record_internal("pr-biz", "anything_ok", "b")  # kind 开放
        self.assertEqual(row["kind"], "anything_ok")
        self.assertEqual(lim.calls, [])  # 限流零消耗
        row = svc.record_internal("pr-biz", "gate_deny", "b")  # 白名单无谓
        self.assertEqual(row["kind"], "gate_deny")
        self.assertEqual(lim.calls, [])

    def test_text_gates_still_apply(self):  # Req: F375
        self._code(lambda: self.svc.record_internal("pr-biz", "k", "b\x07"),
                   "invalid_argument")
        self._code(lambda: self.svc.record_internal("pr-biz", "k", ""),
                   "invalid_argument")
        self._code(lambda: self.svc.record_internal(
            "pr-biz", "k", "b", metadata={"k": "\ud800"}),
            "invalid_argument")
        self._code(lambda: self.svc.record_internal("pr-biz", "k\x1b", "b"),
                   "invalid_argument")  # R2: internal kind 文本闸照走
        self._code(lambda: self.svc.record_internal("pr-biz", "k\ud800", "b"),
                   "invalid_argument")  # R2: 孤代理 kind 同拒（400 类）
        self._code(lambda: self.report(params={
            "kind": "gate_deny", "body": "b",
            "metadata": {"deep": {"k\ud800": 1}}}),
            "invalid_argument")  # R2: 嵌套键孤代理同拒
        self._code(lambda: self.report(params={
            "kind": "gate_deny", "body": "b",
            "metadata": {"deep": {"k\x00": 1}}}), "invalid_argument")
        self._code(lambda: self.svc.record_internal(
            "pr-biz", "k", "b", metadata={"deep": {"k\x1b": 1}}),
            "invalid_argument")  # R2: internal 嵌套键同闸
        self._code(lambda: self.svc.record_internal(
            "pr-biz", "k", "b", task_id="ag-404"), "not_found")  # 存在性照走
        self.assertEqual(self.store.events_v4_all(), [])  # 全拒零账

    def test_nested_uow_refused(self):  # Req: F375
        with self.assertRaises(StorageError), self.store.uow():
            self.svc.record_internal("pr-biz", "k", "b")  # 禁嵌套调用
        self.assertEqual(self.store.events_v4_all(), [])  # 回滚零账


if __name__ == "__main__":
    unittest.main()
