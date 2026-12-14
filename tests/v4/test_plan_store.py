"""Req: F366 — Plan/PlanApplication 模型、转换 helper 与 GitStore 全版本
对象族测试。词汇表/frozen/type 恒值/pl-・pa- id 形/scope 严格升序去重/
content_hash 小写 64hex/task_map ⊆ scope；objects/v4-plans 全版本族
（同 v4_task 款全版本驻留、历史不可变、CAS 跳号、深拷贝、毒写入拒且
重开零 corruption）＋objects/v4-plan-applications 不可变追加族（对象头
version 恒 1、同 id 同载荷幂等返原、异载荷拒）；五处族接线（_empty_
state/overlay/_publish/_replay/_obj_path）、不入 _V4_FAMILIES 折叠族、
v3 objects/plans 缺席；application/plan.py 公开面 F366 四转换＋F367 三
helper（validate_plan_content/validate_only/plan_content_hash）＋
PlanService，model/application __init__ 零登记。
"""
import dataclasses
import json
import re
import types
import unittest

from agorad.api import ApiError
from agorad.application.plan import (
    application_to_data,
    data_to_application,
    data_to_plan,
    plan_to_data,
)
from agorad.gitstore import GitStore, NoActiveUnitOfWork, StorageError
from agorad.model.plan import Plan, PlanApplication, PlanState
from tests import v3_harness as harness

STATES = ("draft", "partially_applied", "applied", "archived")
PLAN_KEYS = ["id", "type", "version", "state", "content",
             "created_by_principal_id", "created_at_ms", "updated_at_ms",
             "archived_at_ms"]
APP_KEYS = ["id", "type", "plan_id", "plan_version", "scope",
            "content_hash", "task_map", "created_by_principal_id",
            "operation_id", "created_at_ms"]


def _plan(pid="pl-0000000000000001", state="draft", **kw):
    d = {"id": pid, "type": "plan", "version": 0, "state": state,
         "content": {"steps": ["a"]}, "created_by_principal_id": "pr-1",
         "created_at_ms": 10, "updated_at_ms": 10, "archived_at_ms": None}
    d.update(kw)
    return d


def _plan_model(**kw):
    fields = dict(id="pl-0000000000000001", type="plan", version=1,
                  state=PlanState.DRAFT, content={"steps": ["a"]},
                  created_by_principal_id="pr-1", created_at_ms=10,
                  updated_at_ms=10, archived_at_ms=None)
    fields.update(kw)
    return Plan(**fields)


def _app(aid="pa-0000000000000001", **kw):
    d = {"id": aid, "type": "plan_application",
         "plan_id": "pl-0000000000000001", "plan_version": 1,
         "scope": ["t1", "t2"], "content_hash": "a" * 64,
         "task_map": {"t1": "ag-1", "t2": "ag-2"},
         "created_by_principal_id": "pr-1", "operation_id": "op-1",
         "created_at_ms": 20}
    d.update(kw)
    return d


def _app_model(**kw):
    fields = dict(id="pa-0000000000000001", type="plan_application",
                  plan_id="pl-0000000000000001", plan_version=1,
                  scope=["t1", "t2"], content_hash="a" * 64,
                  task_map={"t1": "ag-1", "t2": "ag-2"},
                  created_by_principal_id="pr-1", operation_id="op-1",
                  created_at_ms=20)
    fields.update(kw)
    return PlanApplication(**fields)


FAILPOINTS = ("write-object", "write-tree", "commit-tree", "update-ref",
              "memory-publish")


class TestPlanModel(unittest.TestCase):
    def test_vocabulary_fields_and_frozen(self):  # Req: F366
        self.assertTrue(Plan.__dataclass_params__.frozen)
        self.assertTrue(PlanApplication.__dataclass_params__.frozen)
        self.assertEqual([s.value for s in PlanState], list(STATES))
        self.assertEqual([f.name for f in dataclasses.fields(Plan)],
                         PLAN_KEYS)
        self.assertEqual(
            [f.name for f in dataclasses.fields(PlanApplication)], APP_KEYS)
        with self.assertRaises(AttributeError):
            _plan_model().state = PlanState.APPLIED  # frozen 不可变
        with self.assertRaises(AttributeError):
            _app_model().scope = []  # frozen 不可变

    def test_type_and_id_shape(self):  # Req: F366 — type 恒值＋id 形
        for bad in ("plan_v2", "", None, "Plan", 1):
            with self.subTest(bad=bad), self.assertRaises(ApiError):
                _plan_model(type=bad)
        for bad in ("pl-0", "pl-000000000000000", "pl-00000000000000012",
                    "pl-00000000000000XY", "tm-0000000000000001",
                    "pl:0000000000000001", "../etc", ""):
            with self.subTest(bad=bad), self.assertRaises(ApiError):
                _plan_model(id=bad)
        for bad in ("plan", "plan_application_x", None, 1):
            with self.subTest(bad=bad), self.assertRaises(ApiError):
                _app_model(type=bad)
        for bad in ("pa-0", "pa-0000000000000001X", "pa-00000000000000XY",
                    "pl-0000000000000001", "pa:0000000000000001"):
            with self.subTest(bad=bad), self.assertRaises(ApiError):
                _app_model(id=bad)
        self.assertEqual(_plan_model().id, "pl-0000000000000001")
        self.assertEqual(_app_model().id, "pa-0000000000000001")

    def test_plan_scalars_strict(self):  # Req: F366 — bool 拒/int 严格
        for field, bad in (("version", True), ("version", -1),
                           ("version", 1.0),
                           ("created_at_ms", True), ("created_at_ms", 1.5),
                           ("updated_at_ms", False), ("updated_at_ms", "x"),
                           ("archived_at_ms", False),
                           ("archived_at_ms", 1.5),
                           ("archived_at_ms", "x"),
                           ("content", ["a"]), ("content", "x"),
                           ("content", None),
                           ("created_by_principal_id", ""),
                           ("created_by_principal_id", None),
                           ("state", "draft"), ("state", 5)):
            with self.subTest(field=field, bad=bad):
                with self.assertRaises(ApiError) as cm:
                    _plan_model(**{field: bad})
                self.assertEqual(cm.exception.code, "invalid_argument")
        self.assertEqual(_plan_model(version=0).version, 0)  # 待 store 分配
        self.assertIsNone(_plan_model().archived_at_ms)
        self.assertEqual(_plan_model(archived_at_ms=99).archived_at_ms, 99)

    def test_application_scalars_strict(self):  # Req: F366
        for field, bad in (("plan_version", 0), ("plan_version", True),
                           ("plan_version", 1.0),
                           ("plan_id", ""), ("plan_id", None),
                           ("created_at_ms", True), ("created_at_ms", 1.5),
                           ("created_by_principal_id", ""),
                           ("operation_id", ""), ("operation_id", None),
                           ("content_hash", "A" * 64),
                           ("content_hash", "a" * 63),
                           ("content_hash", "a" * 65),
                           ("content_hash", "g" * 64),
                           ("content_hash", None),
                           ("scope", "t1"), ("scope", ("t1", "t2")),
                           ("scope", ["t1", 2]), ("scope", None),
                           ("scope", ["b", "a"]),
                           ("scope", ["t1", "t1"]),
                           ("task_map", []), ("task_map", None)):
            with self.subTest(field=field, bad=bad):
                with self.assertRaises(ApiError) as cm:
                    _app_model(**{field: bad})
                self.assertEqual(cm.exception.code, "invalid_argument")
        self.assertEqual(_app_model(plan_version=1).plan_version, 1)
        self.assertEqual(
            _app_model(scope=["t1"], task_map={"t1": "ag-1"}).scope,
            ["t1"])  # 单元素升序
        self.assertEqual(_app_model(scope=[], task_map={}).scope,
                         [])  # 空即平凡升序
        self.assertEqual(_app_model(task_map={}).task_map, {})  # 空映射合法

    def test_task_map_keys_within_scope(self):  # Req: F366
        for bad in ({"t3": "ag-3"},  # 键 ⊄ scope
                    {"": "ag-1"},  # 空键
                    {1: "ag-1"},  # 非 str 键
                    {"t1": ""}, {"t1": None}, {"t1": 3}):  # 值非空 str
            with self.subTest(bad=bad), self.assertRaises(ApiError):
                _app_model(task_map=bad)


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.injector = harness.FaultInjector()
        for fp in FAILPOINTS:
            self.injector.register(fp)
        self.store = GitStore(self.home.state, injector=self.injector)

    def reopen(self) -> GitStore:
        return GitStore(self.home.state, injector=self.injector)

    def _paths(self, prefix) -> list:
        paths = harness.GitJournalObserver(self.home.state).paths()
        return sorted(p for p in paths if p.startswith(prefix))

    def v4_plan_paths(self) -> list:
        return self._paths("objects/v4-plans/")

    def v4_app_paths(self) -> list:
        return self._paths("objects/v4-plan-applications/")

    def _put(self, store=None, **kw):
        with (store or self.store).uow():
            return (store or self.store).put_plan_v4(_plan(**kw))


class TestPlanStore(_Base):
    def test_put_allocates_versions_and_input_untouched(self):  # Req: F366
        with self.assertRaises(NoActiveUnitOfWork):  # UoW 外写拒
            self.store.put_plan_v4(_plan())
        d = _plan()
        with self.store.uow():
            out = self.store.put_plan_v4(d)
        self.assertEqual(out["version"], 1)  # store 派正 int 版本
        self.assertEqual(d["version"], 0)  # 输入 dict 不被改写
        self.assertEqual(self.store.get_plan_v4("pl-0000000000000001")
                         ["version"], 1)
        for i, state in enumerate(("partially_applied", "applied"),
                                  start=2):  # create/update 各恰一 put
            out = self._put(state=state, updated_at_ms=100 * i)
            self.assertEqual(out["version"], i)
        cur = self.store.get_plan_v4("pl-0000000000000001")
        self.assertEqual((cur["state"], cur["version"]),
                         ("applied", 3))  # 当前取 store 派值
        self.assertIsNone(self.store.get_plan_v4("pl-FFFFFFFFFFFFFFFF"))

    def test_object_path_kind_and_no_v3_plans(self):  # Req: F366
        self._put()
        self._put(state="partially_applied")
        paths = self.v4_plan_paths()
        pat = re.compile(
            r"^objects/v4-plans/[0-9a-f]{2}/[0-9a-f]{2}/"
            r"pl-0000000000000001/[0-9]{20}\.json$")
        for p in paths:
            self.assertRegex(p, pat)
        vs = sorted(int(p.rsplit("/", 1)[1][:20]) for p in paths)
        self.assertEqual(vs, [1, 2])  # 每版本恰一对象
        all_paths = harness.GitJournalObserver(self.home.state).paths()
        self.assertNotIn(
            True, [p.startswith("objects/plans/") for p in all_paths],
            "v3 objects/plans 不得出现")
        obs = harness.GitJournalObserver(self.home.state)
        blob = json.loads(obs.blob(obs.paths()[paths[0]]).decode())
        self.assertEqual((blob["kind"], blob["id"],
                          blob["data"]["version"], blob["data"]["id"],
                          blob["data"]["type"]),
                         ("v4_plan", "pl-0000000000000001", 1,
                          "pl-0000000000000001", "plan"))

    def test_versions_and_at_version(self):  # Req: F366
        self._put(state="draft", updated_at_ms=100)
        self._put(state="partially_applied", updated_at_ms=200)
        self.assertEqual(
            self.store.plan_v4_versions("pl-0000000000000001"),
            [{"version": 1, "state": "draft", "updated_at_ms": 100},
             {"version": 2, "state": "partially_applied",
              "updated_at_ms": 200}])  # 索引元数据升序
        v1 = self.store.plan_v4_at_version("pl-0000000000000001", 1)
        self.assertEqual((v1["state"], v1["updated_at_ms"]),
                         ("draft", 100))  # 精确历史快照
        self.assertEqual(
            self.store.plan_v4_at_version("pl-0000000000000001", 2)
            ["state"], "partially_applied")
        for missing in (0, 3, -1, True, "1", 1.0):  # 非 int 版本 → None
            self.assertIsNone(
                self.store.plan_v4_at_version("pl-0000000000000001",
                                              missing))
        self.assertIsNone(
            self.store.plan_v4_at_version("pl-FFFFFFFFFFFFFFFF", 1))
        self.assertEqual(
            self.store.plan_v4_versions("pl-FFFFFFFFFFFFFFFF"), [])

    def test_all_latest_sorted_by_id(self):  # Req: F366
        self._put(pid="pl-0000000000000002")
        self._put(pid="pl-0000000000000001", state="partially_applied")
        self._put(pid="pl-0000000000000002", state="applied")
        self._put(pid="pl-0000000000000003", state="archived",
                  archived_at_ms=50)
        rows = self.store.plans_v4_all()
        self.assertEqual([r["id"] for r in rows],
                         ["pl-0000000000000001", "pl-0000000000000002",
                          "pl-0000000000000003"])  # id 升序
        self.assertEqual([r["state"] for r in rows],
                         ["partially_applied", "applied", "archived"])
        self.assertEqual([r["version"] for r in rows], [1, 2, 1])
        self.assertEqual(
            self.store.plan_v4_at_version("pl-0000000000000002", 1)
            ["state"], "draft")  # 历史版本保留

    def test_overlay_read_your_writes(self):  # Req: F366
        self.assertIn("v4_plans", self.store._snap)  # _empty_state 接线
        with self.store.uow():
            self.assertIn("v4_plans", self.store._ov)  # overlay 接线
            out = self.store.put_plan_v4(_plan())
            self.assertEqual(
                self.store.get_plan_v4("pl-0000000000000001")["state"],
                "draft")  # 读己之写
            self.assertEqual(
                self.store.plan_v4_at_version(
                    "pl-0000000000000001", out["version"])["version"],
                out["version"])  # overlay 自见
            self.assertEqual(
                [v["version"] for v in
                 self.store.plan_v4_versions("pl-0000000000000001")],
                [out["version"]])
            self.assertEqual(
                [r["id"] for r in self.store.plans_v4_all()],
                ["pl-0000000000000001"])
            self.assertIsNone(  # 外部实例不见
                self.reopen().get_plan_v4("pl-0000000000000001"))
        self.assertEqual(
            self.store.get_plan_v4("pl-0000000000000001")["state"], "draft")

    def test_close_reopen_restores_latest_and_full_history(self):  # Req: F366
        fresh = self.reopen()  # 空状态
        self.assertEqual((fresh.plans_v4_all(),
                          fresh.plan_v4_versions("pl-0000000000000001")),
                         ([], []))
        self._put(state="draft", updated_at_ms=100)
        self._put(state="partially_applied", updated_at_ms=200)
        self._put(state="applied", updated_at_ms=300)
        fresh = self.reopen()
        self.assertEqual(  # 最新
            fresh.get_plan_v4("pl-0000000000000001")["state"], "applied")
        self.assertEqual(  # 全历史驻留
            [v["version"] for v in
             fresh.plan_v4_versions("pl-0000000000000001")], [1, 2, 3])
        self.assertEqual(
            fresh.plan_v4_at_version("pl-0000000000000001", 1)["state"],
            "draft")
        self.assertEqual(
            fresh.plan_v4_at_version("pl-0000000000000001", 2)["state"],
            "partially_applied")

    def test_cas_abort_skips_version_without_duplicates(self):  # Req: F366
        self.injector.arm("update-ref", "before")
        with self.assertRaises(harness.FaultInjected):
            self._put(content={"steps": ["lost"]})
        fresh = self.reopen()  # 弃单不可见
        self.assertIsNone(fresh.get_plan_v4("pl-0000000000000001"))
        self.assertEqual(self.v4_plan_paths(), [])  # 弃单对象不入树
        self.injector.disarm("update-ref")
        out = self._put()
        self.assertEqual(out["version"], 2)  # 同实例高水位只升不降＝跳号
        fresh = self.reopen()  # 重放树：只见到案的 v2
        vers = [v["version"] for v in
                fresh.plan_v4_versions("pl-0000000000000001")]
        self.assertEqual((vers, len(set(vers))), ([2], 1))  # 不重复版本
        out2 = self._put(store=fresh, state="partially_applied")
        self.assertEqual(out2["version"], 3)  # 新实例续号不复用树内既有

    def test_deep_copy_isolation(self):  # Req: F366
        with self.store.uow():
            self.store.put_plan_v4(_plan())
        cur = self.store.get_plan_v4("pl-0000000000000001")
        cur["content"]["steps"] = "hacked"
        self.assertEqual(
            self.store.get_plan_v4("pl-0000000000000001")
            ["content"]["steps"], ["a"])  # 深拷贝隔离
        at = self.store.plan_v4_at_version("pl-0000000000000001", 1)
        at["content"]["steps"] = "hacked"
        self.assertEqual(
            self.store.plan_v4_at_version("pl-0000000000000001", 1)
            ["content"]["steps"], ["a"])
        rows = self.store.plans_v4_all()
        rows[0]["content"]["steps"] = "hacked"
        self.assertEqual(
            self.store.plans_v4_all()[0]["content"]["steps"], ["a"])

    def test_rejects_poison_writes_without_corruption(self):  # Req: F366
        bads = [
            ("unknown_key", _plan(extra=1)),
            ("bad_state_value", _plan(state="flurb")),
            ("bad_state_type", _plan(state=5)),
            ("bad_type", _plan(type="plan_v2")),
            ("bad_created_bool", _plan(created_at_ms=True)),
            ("bad_updated_float", _plan(updated_at_ms=1.5)),
            ("bad_archived_bool", _plan(archived_at_ms=False)),
            ("bad_content_list", _plan(content=["a"])),
            ("creator_empty", _plan(created_by_principal_id="")),
            ("version_nonzero", _plan(version=1)),
            ("version_bool", _plan(version=True)),
            ("version_float", _plan(version=0.0)),
            ("not_dict", ["pl-0000000000000001"]),
            ("not_dict_none", None),
            ("id_colon", _plan(pid="pl:0000000000000001")),
            ("id_empty", _plan(pid="")),
            ("id_traversal", _plan(pid="../etc")),
        ]
        for key in PLAN_KEYS:  # 缺字段：逐键缺席全拒
            bads.append((f"missing_{key}",
                         {k: v for k, v in _plan().items() if k != key}))
        for name, bad in bads:
            with self.subTest(name=name):
                with self.assertRaises(StorageError), self.store.uow():
                    self.store.put_plan_v4(bad)
                fresh = self.reopen()  # 无毒：拒写不落账、重放零 corruption
                self.assertIsNone(fresh.get_plan_v4("pl-0000000000000001"))
                self.assertEqual(
                    fresh.plan_v4_versions("pl-0000000000000001"), [])
                self.assertEqual(self.v4_plan_paths(), [])

    def test_content_json_gate(self):  # Req: F366 — tuple/set/非 str 键拒
        bads = [("tuple", _plan(content={"a": (1, 2)})),
                ("set", _plan(content={"a": {1, 2}})),
                ("int_key", _plan(content={1: "x"})),
                ("nested_tuple", _plan(content={"a": [{"b": (1,)}]}))]
        for name, bad in bads:
            with self.subTest(name=name), self.assertRaises(StorageError):
                with self.store.uow():
                    self.store.put_plan_v4(bad)
        self.assertEqual(self.v4_plan_paths(), [])  # 零落账
        with self.store.uow():  # 自由嵌套 dict 合法
            out = self.store.put_plan_v4(
                _plan(content={"a": {"b": [1, {"c": None}]}}))
        self.assertEqual(out["content"], {"a": {"b": [1, {"c": None}]}})


class TestPlanApplicationStore(_Base):
    def _put_app(self, store=None, **kw):
        with (store or self.store).uow():
            return (store or self.store).put_plan_application_v4(_app(**kw))

    def test_header_version_one_and_path(self):  # Req: F366
        with self.assertRaises(NoActiveUnitOfWork):
            self.store.put_plan_application_v4(_app())
        with self.store.uow():
            out = self.store.put_plan_application_v4(_app())
        self.assertEqual(out["created_at_ms"], 20)  # 载荷原样
        paths = self.v4_app_paths()
        self.assertEqual(len(paths), 1)  # 恰一对象
        self.assertRegex(
            paths[0],
            r"^objects/v4-plan-applications/[0-9a-f]{2}/[0-9a-f]{2}/"
            r"pa-0000000000000001\.json$")  # 无版本段
        obs = harness.GitJournalObserver(self.home.state)
        blob = json.loads(obs.blob(obs.paths()[paths[0]]).decode())
        self.assertEqual((blob["kind"], blob["id"], blob["version"]),
                         ("v4_plan_application", "pa-0000000000000001", 1))
        self.assertEqual(blob["data"]["type"], "plan_application")
        all_paths = harness.GitJournalObserver(self.home.state).paths()
        self.assertNotIn(
            True, [p.startswith("objects/plans/") for p in all_paths],
            "v3 objects/plans 不得出现")

    def test_idempotent_same_payload_different_rejected(self):  # Req: F366
        first = self._put_app()
        again = self._put_app()  # 同 id 同载荷
        self.assertEqual(again, first)  # 幂等返原
        self.assertEqual(len(self.v4_app_paths()), 1)  # 不新增对象
        with self.assertRaises(StorageError):  # 同 id 异载荷
            self._put_app(task_map={"t1": "ag-9"})
        with self.assertRaises(StorageError):
            self._put_app(created_at_ms=30)
        fresh = self.reopen()  # 异载荷拒零 corruption
        cur = fresh.plan_applications_v4_all()
        self.assertEqual(len(cur), 1)
        self.assertEqual(cur[0]["task_map"], {"t1": "ag-1", "t2": "ag-2"})
        self.assertEqual(len(self.v4_app_paths()), 1)

    def test_all_sorted_by_created_then_id(self):  # Req: F366
        self._put_app(aid="pa-0000000000000002", created_at_ms=20)
        self._put_app(aid="pa-0000000000000001", created_at_ms=20)
        self._put_app(aid="pa-0000000000000003", created_at_ms=10)
        rows = self.store.plan_applications_v4_all()
        self.assertEqual([r["id"] for r in rows],
                         ["pa-0000000000000003", "pa-0000000000000001",
                          "pa-0000000000000002"])  # created_at 升序＋id 决胜
        fresh = self.reopen()
        self.assertEqual([r["id"] for r in
                          fresh.plan_applications_v4_all()],
                         ["pa-0000000000000003", "pa-0000000000000001",
                          "pa-0000000000000002"])  # 重放同序

    def test_replay_explicit_branch_not_in_fold_family(self):  # Req: F366
        import agorad.gitstore as gs
        kinds = [kind for _, kind, _ in gs._V4_FAMILIES]
        self.assertNotIn("v4_plan", kinds)  # 不入最新胜出折叠族
        self.assertNotIn("v4_plan_application", kinds)
        self._put_app()
        fresh = self.reopen()  # 显式分支重放
        rows = fresh.plan_applications_v4_all()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0], _app())

    def test_rejects_poison_writes_without_corruption(self):  # Req: F366
        bads = [
            ("unknown_key", _app(extra=1)),
            ("bad_type", _app(type="plan")),
            ("bad_plan_version_zero", _app(plan_version=0)),
            ("bad_plan_version_bool", _app(plan_version=True)),
            ("bad_plan_id_empty", _app(plan_id="")),
            ("bad_scope_desc", _app(scope=["t2", "t1"])),
            ("bad_scope_dup", _app(scope=["t1", "t1"])),
            ("bad_scope_elem_type", _app(scope=["t1", 2])),
            ("bad_scope_not_list", _app(scope="t1")),
            ("bad_hash_upper", _app(content_hash="A" * 64)),
            ("bad_hash_short", _app(content_hash="a" * 63)),
            ("bad_hash_chars", _app(content_hash="g" * 64)),
            ("bad_map_key_outside", _app(task_map={"t3": "ag-3"})),
            ("bad_map_key_empty", _app(task_map={"": "ag-1"})),
            ("bad_map_value_empty", _app(task_map={"t1": ""})),
            ("bad_created_bool", _app(created_at_ms=True)),
            ("bad_created_float", _app(created_at_ms=1.5)),
            ("creator_empty", _app(created_by_principal_id="")),
            ("operation_empty", _app(operation_id="")),
            ("not_dict", ["pa-0000000000000001"]),
            ("not_dict_none", None),
            ("id_colon", _app(aid="pa:0000000000000001")),
            ("id_traversal", _app(aid="../etc")),
        ]
        for key in APP_KEYS:  # 缺字段：逐键缺席全拒
            bads.append((f"missing_{key}",
                         {k: v for k, v in _app().items() if k != key}))
        for name, bad in bads:
            with self.subTest(name=name):
                with self.assertRaises(StorageError), self.store.uow():
                    self.store.put_plan_application_v4(bad)
                fresh = self.reopen()  # 重放零 corruption
                self.assertEqual(fresh.plan_applications_v4_all(), [])
                self.assertEqual(self.v4_app_paths(), [])


class TestConverters(unittest.TestCase):
    def test_plan_roundtrip(self):  # Req: F366 — 模型→dict→模型
        p = _plan_model(state=PlanState.PARTIALLY_APPLIED,
                        updated_at_ms=99)
        d = plan_to_data(p)
        self.assertEqual(d["state"], "partially_applied")  # 枚举→value
        self.assertEqual(d["version"], 0)  # 待 store 派号
        self.assertEqual(d["id"], p.id)
        self.assertEqual(data_to_plan(d).state, PlanState.PARTIALLY_APPLIED)
        for bad in ({"state": "flurb"},  # 未知 state 值
                    {"id": "x"},  # 缺键
                    {**d, "version": True}):  # 错型
            with self.subTest(bad=bad):
                with self.assertRaises(ApiError):  # 契约同闸：坏 dict 全折 ApiError
                    data_to_plan(bad)

    def test_application_roundtrip(self):  # Req: F366
        a = _app_model()
        d = application_to_data(a)
        self.assertEqual(sorted(d), sorted(APP_KEYS))  # 恰十键无 version
        self.assertEqual(data_to_application(d).task_map, a.task_map)
        self.assertEqual(data_to_application(d).scope, a.scope)

    def test_module_surface_four_functions_only(self):  # Req: F366/F367
        import agorad.application.plan as m
        funcs = {n for n, v in vars(m).items()
                 if isinstance(v, types.FunctionType)
                 and getattr(v, "__module__", None) == m.__name__
                 and not n.startswith("_")}  # 公开面（F367 私有 helper 不计）
        self.assertEqual(
            funcs, {"plan_to_data", "data_to_plan", "application_to_data",
                    "data_to_application", "validate_plan_content",
                    "validate_only", "plan_content_hash"})
        # 4 转换＋3 helper（F367 surface 更新）
        services = {n for n, v in vars(m).items()
                    if isinstance(v, type) and n.endswith("Service")
                    and getattr(v, "__module__", None) == m.__name__}
        self.assertEqual(services, {"PlanService"})  # 服务恰 PlanService

    def test_not_registered_in_inits(self):  # Req: F366
        import agorad.application
        import agorad.model
        self.assertNotIn("Plan", vars(agorad.model))
        self.assertNotIn("PlanApplication", vars(agorad.model))
        self.assertNotIn("PlanState", vars(agorad.model))
        self.assertNotIn("plan_to_data", vars(agorad.application))
        self.assertNotIn("data_to_plan", vars(agorad.application))


if __name__ == "__main__":
    unittest.main()
